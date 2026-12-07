"""Founder-approved PD6 v1 text and contract for inactive source preparation."""
from hashlib import sha256
from pathlib import Path

from app.services import ai_consent

VERSION = "d1-pd6-weekly-checkin-review-v1"
PURPOSE = "coach.weekly_checkin_review"
FEATURE = "coach_weekly_review"
CONTRACT_DIGEST = "cba0f178d57b8deb4822b76a5fb85cbd05fa22237d8e79b9da031b9667f20185"
TEXT_DIGESTS = (
    ("en", "23cb5e93b083a318d689471a4f5683e8afb2b3c8fa0f6cdf0b17a68dc19220eb"),
    ("tr", "dcf4e26e1adeb02c29e426f0d3f977b1966caf3f3b47445d8d98698b27c4c1de"),
)


def activation_bindings():
    """Describe the exact entries for a separately authorized source change."""
    policy = ai_consent.Disclosure(
        version=VERSION,
        purpose=PURPOSE,
        categories=("body_metrics", "recovery_ratings", "fitness_checkin"),
        recipients=(("bedrock", "eu.anthropic.claude-sonnet-5-5"),),
        texts=TEXT_DIGESTS,
    )
    texts = {}
    for locale, digest in TEXT_DIGESTS:
        raw = Path(__file__).with_name(f"PD6_DISCLOSURE.{locale}.txt").read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError(f"PD6 {locale} disclosure digest mismatch")
        texts[(VERSION, locale)] = raw.decode("utf-8")
    if ai_consent.contract_digest(policy) != CONTRACT_DIGEST:
        raise ValueError("PD6 contract digest mismatch")
    return {
        "POLICIES": {VERSION: policy},
        "PUBLISHED_TEXTS": texts,
        "LAUNCH_VERSIONS": {PURPOSE: VERSION},
        "BINDINGS": {FEATURE: (PURPOSE, policy.categories)},
    }
