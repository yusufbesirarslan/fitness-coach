from datetime import date, datetime

from app.services import ai_consent, ai_consent_disclosures, ai_spend_guard
from app.services.weekly_review import allowance, candidate


def test_exact_pd6_candidate_remains_inactive():
    entries = candidate.activation_bindings()
    policy = entries["POLICIES"][candidate.VERSION]
    assert ai_consent.contract_digest(policy) == candidate.CONTRACT_DIGEST
    assert all(text.endswith("\n") for text in entries["PUBLISHED_TEXTS"].values())
    assert policy.recipients == (("bedrock", "eu.anthropic.claude-sonnet-5-5"),)
    assert candidate.VERSION not in ai_consent.POLICIES
    assert candidate.PURPOSE not in ai_consent_disclosures.LAUNCH_VERSIONS
    assert candidate.FEATURE not in ai_consent.BINDINGS
    assert not allowance.campaign_configured()
    assert ai_spend_guard.WEEKLY_REVIEW_DAILY_ATTEMPT_LIMIT is None


def test_campaign_window_boundaries_in_istanbul(monkeypatch):
    monkeypatch.setattr(allowance, "APPROVED_BETA_CAMPAIGN",
                        allowance.BetaCampaign(date(2026, 11, 25), frozenset({1})))
    assert allowance.window_for(1, datetime(2026, 11, 24, 20, 59)) is None
    beta = allowance.window_for(1, datetime(2026, 11, 24, 21))
    assert beta.to_context() == {"campaign": "early_adopter", "window_start": "2026-11-25"}
    assert beta.ends_on == date(2026, 12, 25)
    assert allowance.window_for(2, datetime(2026, 11, 24, 21)) is None
    assert allowance.window_for(1, datetime(2026, 12, 24, 21)) is None

    monkeypatch.setattr(allowance, "APPROVED_CAMPAIGN",
                        allowance.Campaign(date(2026, 11, 27)))
    assert allowance.window_for(1, datetime(2026, 11, 26, 20, 59)).ends_on == date(2026, 11, 27)
    public = allowance.window_for(2, datetime(2026, 11, 26, 21))
    assert public.to_context() == {"campaign": "public", "window_start": "2026-11-27"}
    assert public.ends_on == date(2026, 12, 27)
    assert allowance.window_for(1, datetime(2026, 11, 26, 21)) == public
    assert allowance.window_for(1, datetime(2026, 12, 26, 21)).starts_on == date(2026, 12, 27)
    assert allowance.window_for(1, datetime(2027, 2, 24, 21)) is None
