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

Launch MVP (#547 IMPLEMENTATION-02 FD-2) adds client observations to the same
six audited views (no new audit action, so no migration): ``overview`` gains
DAU/WAU/MAU, sessions and the reliability report; ``adoption`` is the
engagement report (screens, features, sessions, last observed screen);
``funnels`` gains the fixed product-flow funnels and feature attempt/fail/
retry; ``retention`` gains first-seen cohorts with exact-day and rolling
D1/D3/D7/D14/D30, active days, return intervals and returning/reactivated
subjects. Every output carries ``DISCLOSURE``: opted-in pseudonymous subjects
only (opt-in bias), subjects rotate at most every 60 days and withdrawal erases
history (both undercount returns), the "last observed screen" is never the
reason a session ended, and sessions without a summary are counted as
unclosed, never inferred.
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
WORKOUT_COMPLETED = "axis_v2_workout_completed"
SESSION_STARTED = "axis_v2_session_started"
SESSION_SUMMARY = "axis_v2_session_summary"
SCREEN_VIEWED = "axis_v2_screen_viewed"
SCREEN_ENGAGEMENT = "axis_v2_screen_engagement"
FLOW_STEP = "axis_v2_flow_step"
FEATURE = "axis_v2_feature_interaction"
APP_ERROR = "axis_v2_app_error"
RETENTION_DAYS = (1, 3, 7, 14, 30)
FLOW_ORDER = {"onboarding": ("started", "step1", "step2", "step3", "step4", "submitted"),
              "plan_create": ("opened", "preview_shown", "accepted"),
              "workout": ("started", "finished"),
              "coach_change": ("shown", "confirmed"),
              "check_in": ("opened", "submitted")}
#: Server authority that closes each client flow (the committed outcome).
FLOW_OUTCOME = {"onboarding": ONBOARDING, "plan_create": PLAN_CREATED,
                "workout": WORKOUT_COMPLETED, "coach_change": CHANGE_CONFIRMED,
                "check_in": None}   # weekly_checkin_submitted is outside the ceiling
DISCLOSURE = {
    "population": "opted-in pseudonymous analytics subjects only (opt-in bias; not all users)",
    "denominators": "every ratio states its numerator and denominator",
    "identity": "a subject rotates at most every 60 days and withdrawal erases its history; "
                "returns across a rotation or withdrawal are not linked (undercount)",
    "sessions": "a session without a summary (killed, crashed, offline) is counted as "
                "unclosed; its length is never inferred",
    "last_screen": "the last observed screen is where observation stopped, never why a "
                   "session or user ended",
    "time": "foreground engaged time only, idle gaps over 60 s excluded, device buckets",
}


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


# ── Launch MVP report sections (FD-2) ───────────────────────────────────────


def _props(variant):
    return dict(part.split("=", 1) for part in variant.split(";")) if variant else {}


def _days_in(win):
    return [win.first_day + timedelta(days=offset) for offset in range(win.days)]


def _rank(counter, key="subjects"):
    ordered = sorted(counter.items(), key=lambda item: (-item[1][key], item[0]))
    return {"most_used": [name for name, _ in ordered[:3]],
            "least_used": [name for name, _ in ordered[::-1][:3]]}


def _activity(rows, win):
    daily, weekly = defaultdict(set), defaultdict(set)
    for subject, _name, _variant, occurred in rows:
        day = istanbul_day(occurred)
        daily[day].add(subject)
        weekly[_iso_week(day)].add(subject)
    out = {"dau": {day.isoformat(): len(daily.get(day, ())) for day in _days_in(win)},
           "wau": {week: len(s) for week, s in sorted(weekly.items())}}
    if win.days >= 30:
        last = win.last_day
        month = set()
        for day, subjects in daily.items():
            if last - timedelta(days=29) <= day <= last:
                month |= subjects
        out["mau_rolling_30d"] = {"ending": last.isoformat(), "subjects": len(month)}
    else:
        out["mau_rolling_30d"] = None     # window shorter than 30 days
    return out


def _sessions(rows):
    started, summaries = defaultdict(int), defaultdict(int)
    entries, durations, screens, ends = (defaultdict(int) for _ in range(4))
    for _subject, name, variant, occurred in rows:
        day = istanbul_day(occurred).isoformat()
        props = _props(variant)
        if name == SESSION_STARTED:
            started[day] += 1
            entries[props.get("entry")] += 1
        elif name == SESSION_SUMMARY:
            summaries[day] += 1
            durations[props.get("duration")] += 1
            screens[props.get("screens")] += 1
            ends[props.get("end")] += 1
    days = sorted(set(started) | set(summaries))
    return {"started": dict(sorted(started.items())),
            "closed_with_summary": dict(sorted(summaries.items())),
            "unclosed": {day: max(0, started.get(day, 0) - summaries.get(day, 0)) for day in days},
            "entry": dict(sorted(entries.items())),
            "duration_buckets": dict(sorted(durations.items())),
            "screens_per_session": dict(sorted(screens.items())),
            "end": dict(sorted(ends.items()))}


def _reliability(rows):
    errors = defaultdict(lambda: {"count": 0, "subjects": set()})
    by_version = defaultdict(int)
    features = defaultdict(lambda: {"outcomes": defaultdict(int), "latency": defaultdict(int),
                                    "retries": 0, "subjects": set(), "failed_subjects": set()})
    for subject, name, variant, _occurred in rows:
        props = _props(variant)
        if name == APP_ERROR:
            key = (props["screen"], props["feature"], props["category"])
            errors[key]["count"] += 1
            errors[key]["subjects"].add(subject)
            by_version[props["app_version"]] += 1
        elif name == FEATURE:
            feature = features[props["feature"]]
            feature["outcomes"][props["outcome"]] += 1
            feature["latency"][props["latency"]] += 1
            feature["retries"] += props["attempt"] == "retry"
            feature["subjects"].add(subject)
            if props["outcome"] in ("failure", "timeout", "rate_limited"):
                feature["failed_subjects"].add(subject)
    return {
        "errors": [{"screen": screen, "feature": feature, "category": category,
                    "count": value["count"], "affected_subjects": len(value["subjects"])}
                   for (screen, feature, category), value in sorted(errors.items())],
        "errors_by_app_version": dict(sorted(by_version.items())),
        "features": {name: {"interactions": sum(v["outcomes"].values()),
                            "outcomes": dict(sorted(v["outcomes"].items())),
                            "failure_rate": _ratio(
                                sum(n for o, n in v["outcomes"].items()
                                    if o in ("failure", "timeout", "rate_limited")),
                                sum(n for o, n in v["outcomes"].items() if o != "cancelled")),
                            "retries": v["retries"],
                            "latency_buckets": dict(sorted(v["latency"].items())),
                            "affected_subjects": _ratio(len(v["failed_subjects"]),
                                                        len(v["subjects"]))}
                     for name, v in sorted(features.items())},
        "crash_data": "Apple crash reports are outside this store (App Store Connect / "
                      "Xcode Organizer); category=exception counts uncaught app errors only",
    }


def _overview_v2(win, now, **kwargs):
    rows = _rows(win.start_utc, win.end_utc, win.floor_utc)
    result = _overview_from(rows, win)
    result["activity"] = _activity(rows, win)
    result["sessions"] = _sessions(rows)
    result["reliability"] = _reliability(rows)
    result["disclosure"] = DISCLOSURE
    return result


def _overview_from(rows, win):
    events = defaultdict(int)
    daily_subjects, weekly_subjects = defaultdict(set), defaultdict(set)
    for subject, name, variant, occurred in rows:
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


def _last_observed_screens(rows):
    """Per closed session: the last screen viewed before its summary. Per
    subject: the last screen viewed in the window (where observation stopped)."""
    last_screen, at_session_end, at_window_end = {}, defaultdict(int), defaultdict(int)
    for subject, name, variant, _occurred in rows:        # ordered by occurred_at
        if name == SCREEN_VIEWED:
            last_screen[subject] = _props(variant)["screen"]
        elif name == SESSION_SUMMARY and subject in last_screen:
            at_session_end[last_screen[subject]] += 1
    for screen in last_screen.values():
        at_window_end[screen] += 1
    return {"before_session_end": dict(sorted(at_session_end.items())),
            "at_window_end": dict(sorted(at_window_end.items())),
            "note": DISCLOSURE["last_screen"]}


def _adoption_v2(win, now, **kwargs):
    result = _adoption(win, now, **kwargs)
    rows = _rows(win.start_utc, win.end_utc, win.floor_utc,
                 names={SCREEN_VIEWED, SCREEN_ENGAGEMENT, FEATURE, SESSION_STARTED,
                        SESSION_SUMMARY})
    screens = defaultdict(lambda: {"views": 0, "subjects": set(), "engaged": defaultdict(int)})
    features = defaultdict(lambda: {"interactions": 0, "subjects": set()})
    for subject, name, variant, _occurred in rows:
        props = _props(variant)
        if name == SCREEN_VIEWED:
            screens[props["screen"]]["views"] += 1
            screens[props["screen"]]["subjects"].add(subject)
        elif name == SCREEN_ENGAGEMENT:
            screens[props["screen"]]["engaged"][props["duration"]] += 1
        elif name == FEATURE:
            features[props["feature"]]["interactions"] += 1
            features[props["feature"]]["subjects"].add(subject)
    screen_out = {name: {"views": v["views"], "subjects": len(v["subjects"]),
                         "engaged_time_buckets": dict(sorted(v["engaged"].items()))}
                  for name, v in sorted(screens.items())}
    feature_out = {name: {"interactions": v["interactions"], "subjects": len(v["subjects"])}
                   for name, v in sorted(features.items())}
    result.update({
        "screens": screen_out, "screen_ranking": _rank(screen_out) if screen_out else None,
        "features": feature_out,
        "feature_ranking": _rank(feature_out) if feature_out else None,
        "sessions": _sessions(rows),
        "last_observed_screen": _last_observed_screens(rows),
        "disclosure": DISCLOSURE})
    return result


def _flow_funnels(rows):
    reached = defaultdict(lambda: defaultdict(set))
    outcomes = defaultdict(set)
    for subject, name, variant, _occurred in rows:
        if name == FLOW_STEP:
            props = _props(variant)
            reached[props["flow"]][props["step"]].add(subject)
        else:
            outcomes[name].add(subject)
    out = {}
    for flow, steps in FLOW_ORDER.items():
        entered = reached[flow][steps[0]]
        out[flow] = {
            "steps": [{"step": step, "subjects": len(reached[flow][step]),
                       "of_entered": _ratio(len(reached[flow][step] & entered), len(entered))}
                      for step in steps],
            "committed_outcome": None if FLOW_OUTCOME[flow] is None else {
                "event": FLOW_OUTCOME[flow],
                "of_entered": _ratio(len(outcomes[FLOW_OUTCOME[flow]] & entered),
                                     len(entered))},
            "side_exits": {step: len(subjects) for step, subjects in sorted(reached[flow].items())
                           if step not in steps}}
    out["onboarding"]["limitation"] = ("only subjects already opted in when onboarding ran are "
                                       "observable; no pre-consent or retroactive capture")
    return out


def _retry_funnel(rows):
    per_feature = defaultdict(lambda: {"attempted": set(), "failed": set(), "retried": set(),
                                       "recovered": set()})
    for subject, name, variant, _occurred in rows:
        if name != FEATURE:
            continue
        props = _props(variant)
        bucket = per_feature[props["feature"]]
        bucket["attempted"].add(subject)
        failed = props["outcome"] in ("failure", "timeout", "rate_limited")
        if failed:
            bucket["failed"].add(subject)
        if props["attempt"] == "retry":
            bucket["retried"].add(subject)
            if props["outcome"] == "success":
                bucket["recovered"].add(subject)
    return {feature: {"attempted": len(b["attempted"]),
                      "failed": _ratio(len(b["failed"]), len(b["attempted"])),
                      "retried_after_failure": _ratio(len(b["retried"] & b["failed"]),
                                                      len(b["failed"])),
                      "recovered_on_retry": _ratio(len(b["recovered"] & b["failed"]),
                                                   len(b["failed"]))}
            for feature, b in sorted(per_feature.items())}


def _funnels_v2(win, now, **kwargs):
    result = _funnels(win, now, **kwargs)
    rows = _rows(win.start_utc, win.end_utc, win.floor_utc,
                 names={FLOW_STEP, FEATURE} | {v for v in FLOW_OUTCOME.values() if v})
    result["flows"] = _flow_funnels(rows)
    result["feature_attempt_fail_retry"] = _retry_funnel(rows)
    result["disclosure"] = DISCLOSURE
    return result


def _first_seen_retention(win, now):
    """First-seen cohorts (first stored event of a subject in the live table,
    cohort day inside the window). Exact = active ON day N; rolling = active
    on ANY day 1..N. Immature cohorts are None; a cohort on the live table's
    first day is marked ``left_censored`` (the subject may predate it)."""
    rows = _rows(win.floor_utc, min(win.end_utc + timedelta(days=31), now + timedelta(seconds=1)),
                 win.floor_utc)
    active = defaultdict(set)
    first = {}
    for subject, _name, _variant, occurred in rows:
        day = istanbul_day(occurred)
        active[subject].add(day)
        first.setdefault(subject, day)
    floor_day = istanbul_day(win.floor_utc)
    cohorts = defaultdict(list)
    for subject, day in first.items():
        if win.first_day <= day <= win.last_day:
            cohorts[day].append(subject)
    exact, rolling = {}, {}
    for day, subjects in sorted(cohorts.items()):
        key = day.isoformat()
        exact[key], rolling[key] = {"cohort": len(subjects)}, {"cohort": len(subjects)}
        if day == floor_day:
            exact[key]["left_censored"] = rolling[key]["left_censored"] = True
        for horizon in RETENTION_DAYS:
            if not _mature(day, horizon, now) or horizon > win.window_days - 2:
                exact[key][f"d{horizon}"] = rolling[key][f"d{horizon}"] = None
                continue
            target = day + timedelta(days=horizon)
            exact[key][f"d{horizon}"] = _ratio(
                sum(target in active[s] for s in subjects), len(subjects))
            rolling[key][f"d{horizon}"] = _ratio(
                sum(any(day < d <= target for d in active[s]) for s in subjects), len(subjects))
    in_window = {s: {d for d in days if win.first_day <= d <= win.last_day}
                 for s, days in active.items()}
    in_window = {s: days for s, days in in_window.items() if days}
    active_days = defaultdict(int)
    intervals = defaultdict(int)
    for days in in_window.values():
        active_days[str(len(days)) if len(days) < 8 else "8+"] += 1
        ordered = sorted(days)
        for before, after in zip(ordered, ordered[1:]):
            gap = (after - before).days
            intervals["1" if gap == 1 else "2_3" if gap <= 3 else "4_7" if gap <= 7
                      else "8_14" if gap <= 14 else "15+"] += 1
    weeks = sorted({_iso_week(d) for days in in_window.values() for d in days})
    returning, reactivated = {}, {}
    for index, week in enumerate(weeks):
        this = {s for s, days in active.items() if any(_iso_week(d) == week for d in days)}
        earlier = {s for s, days in active.items() if any(_iso_week(d) < week for d in days)}
        previous = weeks[index - 1] if index else None
        prev_active = ({s for s, days in active.items()
                        if any(_iso_week(d) == previous for d in days)} if previous else set())
        returning[week] = len(this & earlier)
        reactivated[week] = len((this & earlier) - prev_active)
    return {"first_seen_exact": exact, "first_seen_rolling": rolling,
            "active_days_per_subject": dict(sorted(active_days.items())),
            "return_interval_days": dict(sorted(intervals.items())),
            "returning_subjects_weekly": returning,
            "reactivated_subjects_weekly": reactivated,
            "definitions": {"active": "any stored event (client or server) on an Istanbul day",
                            "exact": "active on exactly day N after the cohort day",
                            "rolling": "active on any day 1..N after the cohort day",
                            "returning": "active this ISO week and in an earlier week",
                            "reactivated": "returning, but inactive in the previous ISO week"}}


def _retention_v2(win, now, **kwargs):
    result = _retention(win, now, **kwargs)
    result.update(_first_seen_retention(win, now))
    result["disclosure"] = DISCLOSURE
    return result


_VIEWS = {"overview": _overview_v2, "journeys_list": _journeys, "journey_view": _journey,
          "funnels": _funnels_v2, "adoption": _adoption_v2, "retention": _retention_v2}
