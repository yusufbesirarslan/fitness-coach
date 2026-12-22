"""PD6 authorization and one selected provider route."""
import json

from flask import current_app

from app.services import ai, ai_consent, ai_input_budget, ai_launch, ai_spend_guard, health_consent

from . import allowance, contract

FLAG = "FITX_WEEKLY_CHECKIN_AI_REVIEW_ENABLED"
FEATURE = "coach_weekly_review"
WORKOUT_FEATURE = "coach_weekly_review_workouts"
WORKOUT_VERSION = "d1-pd6-weekly-checkin-review-v2"
WORKOUT_ROUTE = ("bedrock", "eu.anthropic.claude-sonnet-5-5")
PURPOSE = "coach.weekly_checkin_review"
WORKOUT_BINDING = (PURPOSE, ("body_metrics", "recovery_ratings", "fitness_checkin", "training_history"))


def expanded(authority):
    return authority.feature == WORKOUT_FEATURE and authority.version == WORKOUT_VERSION


def _require_feature(owner, authority):
    select = getattr(ai_launch, "select_operation_feature", None)
    feature = authority.feature
    if feature == WORKOUT_FEATURE:
        if (select is None or not expanded(authority)
                or ai_consent.BINDINGS.get(feature) != WORKOUT_BINDING
                or ai.heavy_primary_route() != WORKOUT_ROUTE):
            raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    elif feature != FEATURE:
        raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    if select is not None and select(owner, FEATURE) != feature:
        raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")


def enabled():
    return current_app.config.get(FLAG) is True


def _require_policy():
    binding = ai_consent.BINDINGS.get(FEATURE)
    if (not enabled() or binding is None or binding[0] != PURPOSE
            or ai_input_budget.normalize_feature(FEATURE) != FEATURE
            or not allowance.campaign_configured()):
        raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    ai_launch.require_runtime()


def capture_intent(owner):
    """Snapshot operation authority before the canonical writer takes its lock."""
    if not enabled():
        return None
    intent = {"health_generation": health_consent.current_generation(), "authority": None}
    try:
        _require_policy()
        route = ai.heavy_primary_route()
        begin_selected = getattr(ai_consent, "begin_selected_operation", None)
        if begin_selected is None:
            # The existing v1 admission remains authoritative on this stack.
            ai_launch.admit_endpoint(owner, FEATURE)
            authority = ai_consent.begin_operation(owner, FEATURE, *route)
        else:
            authority = begin_selected(owner, FEATURE, *route)
            _require_feature(owner, authority)
        intent["authority"] = authority.to_context()
    except Exception as error:
        current_app.logger.info("weekly_review event=authority_not_captured type=%s",
                                type(error).__name__)
    return intent


def authorize(owner, context):
    _require_policy()
    authority = ai_consent.OperationAuthority.from_context(owner, context["authority"])
    _require_feature(owner, authority)
    ai_launch.admit_endpoint(owner, authority.feature)
    ai_consent.authorize_operation(authority)
    return authority


def request_message(language, evidence):
    return json.dumps({
        "language": language, "evidence": contract.provider_evidence(evidence),
        "suggested_actions": contract.suggested_actions(evidence),
    }, ensure_ascii=False, separators=(",", ":"))


def review(owner, language, evidence, authority):
    _require_policy()
    use_workouts = expanded(authority)
    if use_workouts != ("workouts" in evidence):
        raise ai_consent.ConsentDenied("AI_CONSENT_PATH_UNAVAILABLE")
    _require_feature(owner, authority)
    message = request_message(language, evidence)
    with ai_spend_guard.subject_scope(owner), ai_consent.operation_scope(authority):
        messages = [{"role": "user", "content": message}]
        if use_workouts:
            completion = ai._heavy_complete(
                messages, system_prompt=contract.INSTRUCTIONS + contract.WORKOUT_INSTRUCTIONS,
                max_tokens=contract.MAX_OUTPUT_TOKENS, temperature=0.0,
                feature="coach_weekly_review_workouts",
            )
        else:
            completion = ai._heavy_complete(
                messages, system_prompt=contract.INSTRUCTIONS, max_tokens=contract.MAX_OUTPUT_TOKENS,
                temperature=0.0, feature="coach_weekly_review",
            )
    recipients = {"bedrock"} if use_workouts else {"bedrock", "openai"}
    if completion.truncated or completion.provider not in recipients:
        raise contract.InvalidReview()
    return contract.validate(completion.text, language, evidence)
