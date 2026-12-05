"""PD6-only logical allowance. Check-in workers own transaction boundaries."""
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select

from app.extensions import db
from app.models import WeeklyReviewAdmission
from app.timeutil import app_date_of

FAMILY = "weekly_checkin_evaluation"
LIMIT = 5
WINDOW_DAYS = 30
PUBLIC_WINDOWS = 3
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


# The approved cap does not establish a production grant or its dates.
APPROVED_CAMPAIGN = None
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


def remaining(owner, window):
    used = db.session.execute(select(func.count()).select_from(WeeklyReviewAdmission)
        .filter_by(user_id=owner, window_start=window)
        .where(WeeklyReviewAdmission.state.in_((RESERVED, CHARGED)))).scalar_one()
    return max(0, LIMIT - used)


def reserve(owner, week, window):
    """The caller holds the owner fence through the dispatch marker commit."""
    if db.session.get(WeeklyReviewAdmission, (owner, week)) is not None:
        return None, "weekly_slot_used"
    if window is None:
        return None, "allowance_unavailable"
    if remaining(owner, window) == 0:
        return None, "allowance_exhausted"
    admission = WeeklyReviewAdmission(
        user_id=owner, week_start=week, window_start=window, state=RESERVED)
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
