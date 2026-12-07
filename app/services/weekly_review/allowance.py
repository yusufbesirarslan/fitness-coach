"""PD6-only logical allowance. Check-in workers own transaction boundaries."""
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select

from app.extensions import db
from app.models import WeeklyReviewAdmission
from app.services.mobile_weekly_checkin.contract import week_start
from app.timeutil import app_date_of

FAMILY = "weekly_checkin_evaluation"
LIMIT = 5
WINDOW_DAYS = 30
PUBLIC_WINDOWS = 3
BETA_LEDGER_OFFSET = timedelta(weeks=6)
RESERVED = "reserved"
CHARGED = "charged"
RESTORED = "restored"


@dataclass(frozen=True)
class Campaign:
    """Source-approved grant periods, anchored to an Istanbul calendar date."""

    starts_on: date


@dataclass(frozen=True)
class BetaCampaign:
    """One Early Adopter window, using an authorized server-side cohort."""

    starts_on: date
    owners: frozenset[int]


@dataclass(frozen=True)
class CampaignWindow:
    campaign: str
    starts_on: date
    ends_on: date

    def to_context(self):
        return {"campaign": self.campaign, "window_start": self.starts_on.isoformat()}

    @property
    def ledger_window_start(self):
        # Public rows already store the actual start. For beta, store a date
        # six weeks earlier. For a shared stored date, beta and public then
        # have disjoint admission weeks even when a window spans six weeks.
        if self.campaign == "early_adopter":
            return self.starts_on - BETA_LEDGER_OFFSET
        return self.starts_on


# First-public campaign, founder decision D3 (2026-12-07): starts on the
# Europe/Istanbul date 2026-12-09, PUBLIC_WINDOWS x WINDOW_DAYS. If activation
# misses this date, re-pin to the actual approved start (same duration).
APPROVED_CAMPAIGN = Campaign(starts_on=date(2026, 12, 9))
APPROVED_BETA_CAMPAIGN = None


def campaign_configured():
    return APPROVED_CAMPAIGN is not None or APPROVED_BETA_CAMPAIGN is not None


def window_for(owner, now):
    today = app_date_of(now)
    public = APPROVED_CAMPAIGN
    if public is not None and today >= public.starts_on:
        elapsed = (today - public.starts_on).days
        if elapsed >= WINDOW_DAYS * PUBLIC_WINDOWS:
            return None
        start = public.starts_on + timedelta(days=elapsed // WINDOW_DAYS * WINDOW_DAYS)
        return CampaignWindow("public", start, start + timedelta(days=WINDOW_DAYS))

    beta = APPROVED_BETA_CAMPAIGN
    if beta is None or owner not in beta.owners:
        return None
    end = beta.starts_on + timedelta(days=WINDOW_DAYS)
    if public is not None:
        end = min(end, public.starts_on)
    if not beta.starts_on <= today < end:
        return None
    return CampaignWindow("early_adopter", beta.starts_on, end)


def _window_admissions(owner, window):
    # Count the original 30-day window even if beta was later cut short.
    return (select(func.count()).select_from(WeeklyReviewAdmission)
            .filter_by(user_id=owner, window_start=window.ledger_window_start)
            .where(WeeklyReviewAdmission.week_start >= week_start(window.starts_on),
                   WeeklyReviewAdmission.week_start < window.starts_on + timedelta(days=WINDOW_DAYS)))


def remaining(owner, window):
    """Return the refundable credit balance in the existing v2 response."""
    query = _window_admissions(owner, window).where(
        WeeklyReviewAdmission.state.in_((RESERVED, CHARGED)))
    used = db.session.execute(query).scalar_one()
    return max(0, LIMIT - used)


def reserve(owner, week, window):
    """The caller holds the owner fence through the dispatch marker commit."""
    if db.session.get(WeeklyReviewAdmission, (owner, week)) is not None:
        return None, "weekly_slot_used"
    if window is None:
        return None, "allowance_unavailable"
    if db.session.execute(_window_admissions(owner, window)).scalar_one() >= LIMIT:
        return None, "allowance_exhausted"
    admission = WeeklyReviewAdmission(
        user_id=owner, week_start=week, window_start=window.ledger_window_start, state=RESERVED)
    db.session.add(admission)
    return admission, None


def admission_for(checkin):
    if checkin.review_admission_week is None:
        return None
    return db.session.get(
        WeeklyReviewAdmission, (checkin.user_id, checkin.review_admission_week),
        populate_existing=True,
    )


def restore_erased_checkins(owner):
    """Release pending units while retaining minimal account billing evidence."""
    return WeeklyReviewAdmission.query.filter_by(user_id=owner, state=RESERVED).update(
        {"state": RESTORED}, synchronize_session=False)
