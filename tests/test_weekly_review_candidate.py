from datetime import date, datetime

from app.services import ai_consent, ai_consent_disclosures, ai_spend_guard
from app.services.weekly_review import allowance, candidate


def test_exact_pd6_binding_is_installed_from_the_descriptor():
    """Activation A: the live registries equal the pinned descriptor exactly."""
    entries = candidate.activation_bindings()
    policy = entries["POLICIES"][candidate.VERSION]
    assert ai_consent.contract_digest(policy) == candidate.CONTRACT_DIGEST
    assert all(text.endswith("\n") for text in entries["PUBLISHED_TEXTS"].values())
    assert policy.recipients == (("bedrock", "eu.anthropic.claude-sonnet-5-5"),)
    assert ai_consent.POLICIES[candidate.VERSION] == policy
    assert ai_consent.contract_digest(ai_consent.POLICIES[candidate.VERSION]) == candidate.CONTRACT_DIGEST
    for key, text in entries["PUBLISHED_TEXTS"].items():
        assert ai_consent_disclosures.PUBLISHED_TEXTS[key] == text
    assert ai_consent_disclosures.localized_texts(policy) is not None
    assert ai_consent_disclosures.LAUNCH_VERSIONS[candidate.PURPOSE] == candidate.VERSION
    assert ai_consent.BINDINGS[candidate.FEATURE] == entries["BINDINGS"][candidate.FEATURE]
    assert allowance.APPROVED_CAMPAIGN == allowance.Campaign(date(2026, 12, 9))
    assert allowance.APPROVED_BETA_CAMPAIGN is None
    assert allowance.campaign_configured()
    assert ai_spend_guard.WEEKLY_REVIEW_DAILY_ATTEMPT_LIMIT == 200
    # /ai-allowances v1 still lists exactly the 5 ordered features (the mobile
    # decoder refuses a 6th); PD6 is charged in its own family.
    from app.services.ai_allowances import policy as allowance_policy
    assert len(allowance_policy.SUPPORTED_FEATURES) == 5
    assert "coach_weekly_review" not in allowance_policy.SUPPORTED_FEATURES


def test_bound_campaign_windows():
    assert allowance.window_for(1, datetime(2026, 12, 8, 20, 59)) is None
    first = allowance.window_for(1, datetime(2026, 12, 8, 21))
    assert first.to_context() == {"campaign": "public", "window_start": "2026-12-09"}
    assert allowance.window_for(1, datetime(2027, 1, 7, 21)).starts_on == date(2027, 1, 8)
    assert allowance.window_for(1, datetime(2027, 3, 8, 20, 59)).starts_on == date(2027, 2, 7)
    assert allowance.window_for(1, datetime(2027, 3, 8, 21)) is None


def test_campaign_window_boundaries_in_istanbul(monkeypatch):
    monkeypatch.setattr(allowance, "APPROVED_CAMPAIGN", None)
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
