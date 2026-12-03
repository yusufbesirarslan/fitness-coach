"""The ONE read boundary of the first-party analytics event store (Phase 2).

Founder F3 (#547 c7351386168), packet P2-1. Fixed, parameterized views over
``product_analytics_event`` ONLY: never the account, consent, preference,
outbox or erasure tables, no arbitrary SQL, no free text, no export. The only
caller is ``reporting`` (AST gate), after access, authorization, audit and the
restore fence passed.

* Read-only transaction; on PostgreSQL ``SET TRANSACTION READ ONLY``, a 10 s
  ``statement_timeout`` and, once bound, the dedicated least-privilege role
  (``REPORT_DATABASE_ROLE``, None: activation prerequisite). Reads use the
  primary connection, so a committed withdrawal/erasure is always visible.
* Read-time age fence: rows older than the live Model C window
  (``settings.event_age_limits``) are never returned, even if physical deletion
  lags. The range is Istanbul days, default 28, capped at that window.
* Output: Istanbul times, event names, variants, counts and keyed 16-hex
  journey handles (``store.subject_ref``); never the pseudonym, an account id or
  anything else. 50 handles per page, at most 500 events per journey.
* Ratios carry numerator AND denominator; immature cohorts are ``None``.
"""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import text

from app.extensions import db
from app.models import ProductAnalyticsEvent
from app.services.product_analytics import settings, store

ISTANBUL = ZoneInfo("Europe/Istanbul")
DEFAULT_DAYS = 28
PAGE_SIZE = 50
JOURNEY_MAX_EVENTS = 500
MAX_ROWS = 200_000
STATEMENT_TIMEOUT_MS = 10_000
#: Dedicated least-privilege PostgreSQL role for report reads. NONE: the role
#: does not exist yet (provisioning is an activation prerequisite).
REPORT_DATABASE_ROLE = None
VIEWS = ("overview", "journeys_list", "journey_view", "funnels", "adoption", "retention")
MEANINGFUL = frozenset({"axis_v2_training_plan_proposed", "axis_v2_training_plan_created",
                        "axis_v2_coach_reply_completed", "axis_v2_coach_change_proposed",
                        "axis_v2_coach_change_confirmed"})
ONBOARDING = "axis_v2_onboarding_completed"
PLAN_CREATED = "axis_v2_training_plan_created"
PLAN_PROPOSED = "axis_v2_training_plan_proposed"
COACH_REPLY = "axis_v2_coach_reply_completed"
CHANGE_PROPOSED = "axis_v2_coach_change_proposed"
CHANGE_CONFIRMED = "axis_v2_coach_change_confirmed"


class ReportRefused(ValueError):
    """The request is outside the fixed contract; nothing was read."""


@dataclass(frozen=True)
class Window:
    first_day: date
    last_day: date
    start_utc: datetime
    end_utc: datetime
    floor_utc: datetime        # age fence: nothing older is ever read
    window_days: int           # the live window cap (report_window_days)

    @property
    def days(self):
        return (self.last_day - self.first_day).days + 1


def istanbul_day(moment):
    return moment.replace(tzinfo=ZoneInfo("UTC")).astimezone(ISTANBUL).date()


def _utc(day):
    return (datetime.combine(day, time.min, ISTANBUL).astimezone(ZoneInfo("UTC"))
            .replace(tzinfo=None))


def window(policy, now, *, first_day=None, last_day=None):
    """The validated report window (Istanbul days, inclusive)."""
    today = istanbul_day(now)
    cap = settings.report_window_days(policy)
    last_day = last_day or today
    first_day = first_day or (last_day - timedelta(days=DEFAULT_DAYS - 1))
    if not isinstance(first_day, date) or not isinstance(last_day, date):
        raise ReportRefused("range_invalid")
    if first_day > last_day or last_day > today:
        raise ReportRefused("range_invalid")
    floor = now - settings.event_age_limits(policy)["c"]
    if (last_day - first_day).days + 1 > cap or _utc(first_day) < _utc(istanbul_day(floor)):
        raise ReportRefused("range_outside_retention")
    return Window(first_day, last_day, max(_utc(first_day), floor),
                  _utc(last_day + timedelta(days=1)), floor, cap)


def _begin_read_only():
    bind = db.session.get_bind()
    if bind.dialect.name == "postgresql":
        db.session.execute(text("SET TRANSACTION READ ONLY"))
        db.session.execute(text("SELECT set_config('statement_timeout', :ms, true)"),
                           {"ms": str(STATEMENT_TIMEOUT_MS)})
        if REPORT_DATABASE_ROLE is not None:
            db.session.execute(text("SELECT set_config('role', :role, true)"),
                               {"role": REPORT_DATABASE_ROLE})


def _rows(start, end, floor, *, names=None, limit=MAX_ROWS):
    query = (db.session.query(ProductAnalyticsEvent.subject, ProductAnalyticsEvent.name,
                              ProductAnalyticsEvent.variant, ProductAnalyticsEvent.occurred_at)
             .filter(ProductAnalyticsEvent.occurred_at >= max(start, floor),
                     ProductAnalyticsEvent.occurred_at < end))
    if names is not None:
        query = query.filter(ProductAnalyticsEvent.name.in_(sorted(names)))
    rows = query.order_by(ProductAnalyticsEvent.occurred_at).limit(limit + 1).all()
    if len(rows) > limit:
        raise ReportRefused("range_too_large")
    return rows


def _iso_week(day):
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


def _ratio(numerator, denominator):
    return {"numerator": numerator, "denominator": denominator}


def run(view, win, now, *, handle=None, after=None, subject=None):
    """Run ONE fixed view inside a read-only transaction. Returns plain data."""
    if view not in VIEWS:
        raise ReportRefused("view_unknown")
    try:
        _begin_read_only()
        result = _VIEWS[view](win, now, handle=handle, after=after, subject=subject)
        db.session.rollback()
        return result
    except Exception:
        db.session.rollback()
        raise


def resolve_handle(handle, win):
    """The pseudonym behind a journey handle inside the window, or None.
    Internal only (the audit needs it); never returned to a caller."""
    if not isinstance(handle, str) or len(handle) != 16 or not set(handle) <= set(
            "0123456789abcdef"):
        raise ReportRefused("handle_invalid")
    try:
        _begin_read_only()
        subjects = [subject for (subject,) in (
            db.session.query(ProductAnalyticsEvent.subject).distinct()
            .filter(ProductAnalyticsEvent.occurred_at >= win.start_utc,
                    ProductAnalyticsEvent.occurred_at < win.end_utc).all())]
        db.session.rollback()
    except Exception:
        db.session.rollback()
        raise
    for subject in subjects:
        if store.subject_ref(subject) == handle:
            return subject
    return None


def _overview(win, now, **_):
    events = defaultdict(int)
    daily_subjects, weekly_subjects = defaultdict(set), defaultdict(set)
    for subject, name, variant, occurred in _rows(win.start_utc, win.end_utc, win.floor_utc):
        day = istanbul_day(occurred)
        events[(day.isoformat(), name, variant)] += 1
        daily_subjects[day.isoformat()].add(subject)
        weekly_subjects[_iso_week(day)].add(subject)
    return {
        "window": [win.first_day.isoformat(), win.last_day.isoformat()],
        "events": [{"day": day, "event": name, "variant": variant, "count": count}
                   for (day, name, variant), count in sorted(events.items())],
        "observed_subjects_daily": {day: len(s) for day, s in sorted(daily_subjects.items())},
        "observed_subjects_weekly": {week: len(s) for week, s in sorted(weekly_subjects.items())},
    }


def _journeys(win, now, *, after=None, **_):
    summary = {}
    for subject, _name, _variant, occurred in _rows(win.start_utc, win.end_utc, win.floor_utc):
        first, last, count = summary.get(subject, (occurred, occurred, 0))
        summary[subject] = (min(first, occurred), max(last, occurred), count + 1)
    handles = sorted((store.subject_ref(subject), values) for subject, values in summary.items())
    if after is not None:
        handles = [item for item in handles if item[0] > after]
    page = handles[:PAGE_SIZE]
    return {
        "window": [win.first_day.isoformat(), win.last_day.isoformat()],
        "journeys": [{"handle": ref, "first_seen": _local(first), "last_seen": _local(last),
                      "events": count} for ref, (first, last, count) in page],
        "next_after": page[-1][0] if len(handles) > PAGE_SIZE else None,
    }


def _local(moment):
    return (moment.replace(tzinfo=ZoneInfo("UTC")).astimezone(ISTANBUL)
            .replace(microsecond=0).isoformat())


def _journey(win, now, *, handle=None, subject=None, **_):
    if subject is None:
        return {"handle": handle, "events": [], "truncated": False}
    rows = (db.session.query(ProductAnalyticsEvent.name, ProductAnalyticsEvent.variant,
                             ProductAnalyticsEvent.occurred_at)
            .filter(ProductAnalyticsEvent.subject == subject,
                    ProductAnalyticsEvent.occurred_at >= win.start_utc,
                    ProductAnalyticsEvent.occurred_at < win.end_utc)
            .order_by(ProductAnalyticsEvent.occurred_at, ProductAnalyticsEvent.name,
                      ProductAnalyticsEvent.variant)
            .limit(JOURNEY_MAX_EVENTS + 1).all())
    return {"handle": handle,
            "events": [{"at": _local(occurred), "event": name, "variant": variant}
                       for name, variant, occurred in rows[:JOURNEY_MAX_EVENTS]],
            "truncated": len(rows) > JOURNEY_MAX_EVENTS}


def _anchors(win, now, lookahead):
    """Onboarding cohort anchors (first onboarding event per subject in range)
    and the subjects' later events within ``lookahead`` days."""
    anchors = {}
    for subject, name, _v, occurred in _rows(win.start_utc, win.end_utc, win.floor_utc,
                                              names={ONBOARDING}):
        anchors.setdefault(subject, occurred)
    later = defaultdict(list)
    if anchors:
        horizon = min(win.end_utc + timedelta(days=lookahead), now + timedelta(seconds=1))
        for subject, name, variant, occurred in _rows(win.start_utc, horizon, win.floor_utc):
            if subject in anchors:
                later[subject].append((name, variant, occurred))
    return anchors, later


def _mature(anchor_day, days, now):
    return anchor_day + timedelta(days=days + 1) <= istanbul_day(now)


def _funnels(win, now, **_):
    anchors, later = _anchors(win, now, 8)
    cohorts = defaultdict(lambda: {"denominator": 0, "paths": defaultdict(int), "mature": True})
    for subject, anchor in anchors.items():
        day = istanbul_day(anchor)
        cohort = cohorts[_iso_week(day)]
        cohort["denominator"] += 1
        cohort["mature"] = cohort["mature"] and _mature(day, 8, now)
        plans = sorted((occurred, variant) for name, variant, occurred in later[subject]
                       if name == PLAN_CREATED and anchor <= occurred <= anchor + timedelta(days=7))
        if plans:
            cohort["paths"][plans[0][1]] += 1
    weekly = defaultdict(lambda: defaultdict(int))
    for _s, name, variant, occurred in _rows(win.start_utc, win.end_utc, win.floor_utc,
                                             names={PLAN_PROPOSED, PLAN_CREATED, CHANGE_PROPOSED,
                                                    CHANGE_CONFIRMED}):
        weekly[_iso_week(istanbul_day(occurred))][(name, variant)] += 1
    today_week = _iso_week(istanbul_day(now))
    return {
        "onboarding_to_plan_7d": {
            week: (None if not c["mature"] else {
                path: _ratio(n, c["denominator"]) for path, n in sorted(c["paths"].items())}
                   | {"any": _ratio(sum(c["paths"].values()), c["denominator"])})
            for week, c in sorted(cohorts.items())},
        "plan_proposal_acceptance": {
            week: None if week >= today_week else {
                "preview": _ratio(counts[(PLAN_CREATED, "path=ai_preview_accepted")],
                                  counts[(PLAN_PROPOSED, "")]),
                "coach_training": _ratio(counts[(CHANGE_CONFIRMED, "domain=training")],
                                         counts[(CHANGE_PROPOSED, "domain=training")])}
            for week, counts in sorted(weekly.items())},
    }


def _adoption(win, now, **_):
    anchors, later = _anchors(win, now, 8)
    cohorts = defaultdict(lambda: [0, 0, True])
    for subject, anchor in anchors.items():
        day = istanbul_day(anchor)
        cohort = cohorts[_iso_week(day)]
        cohort[1] += 1
        cohort[2] = cohort[2] and _mature(day, 8, now)
        if any(name == COACH_REPLY and anchor <= occurred <= anchor + timedelta(days=7)
               for name, _v, occurred in later[subject]):
            cohort[0] += 1
    return {"coach_adoption_7d": {week: (_ratio(n, d) if mature else None)
                                  for week, (n, d, mature) in sorted(cohorts.items())}}


def _retention(win, now, **_):
    anchors, later = _anchors(win, now, 31)
    window_days = win.window_days
    out = defaultdict(dict)
    for horizon in (1, 7, 30):
        cohorts = defaultdict(lambda: [0, 0])
        for subject, anchor in anchors.items():
            day = istanbul_day(anchor)
            if not _mature(day, horizon, now) or horizon > window_days - 2:
                continue
            target = day + timedelta(days=horizon)
            cohorts[day.isoformat()][1] += 1
            if any(name in MEANINGFUL and istanbul_day(occurred) == target
                   for name, _v, occurred in later[subject]):
                cohorts[day.isoformat()][0] += 1
        for day in sorted({istanbul_day(a).isoformat() for a in anchors.values()}):
            out[day][f"d{horizon}"] = _ratio(*cohorts[day]) if day in cohorts else None
    return {"retention": dict(sorted(out.items()))}


_VIEWS = {"overview": _overview, "journeys_list": _journeys, "journey_view": _journey,
          "funnels": _funnels, "adoption": _adoption, "retention": _retention}
