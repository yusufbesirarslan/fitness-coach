"""Read-only effective-runtime report for the Tier 1 preflight.

Run INSIDE the staging web container with the application's own Python
(`docker exec -i <web> python - < inspect_runtime.py`, under the authorized
deployment scope). It never creates the app (no migration, no provider call,
no DB/Redis connection) and prints ONE JSON object with only allowlisted,
non-secret values: integers, booleans, model ids, routing, revision and the
fixed soft-error texts. No URL, key, token, password or connection string is
read or printed (REDIS_URL is reduced to a boolean).
"""
import json
import os

FLAG_ENV = (  # booleans only, raw env value reduced to "1"/"0"/None
    "AI_COACH_PLAN_MUTATION_TOOLS_ENABLED", "FITX_COACH_CONVERSATIONS_ENABLED",
    "AI_COACH_CONVERSATION_CONTEXT", "AI_MEMORY_ENABLED", "AI_ADAPTIVE_PLAN_CONTEXT",
    "AI_CHAT_QUOTA_ENABLED", "AI_RECOVERY_ENABLED", "AI_SPEND_GUARD_ENABLED", "BEDROCK_ENABLED",
    "AI_ALLOWANCE_LEDGER_ENABLED", "AI_TRAINING_ALLOWANCE_ENFORCEMENT_ENABLED",
    "AI_PREMIUM_ALLOWANCE_ENFORCEMENT_ENABLED", "ACCOUNT_ELIGIBILITY_ENABLED", "MOBILE_AUTH_ENABLED",
)


def _flag(name):
    raw = os.environ.get(name)
    if raw is None:
        return None
    return "1" if raw.strip() == "1" else "0"


def main():
    from app import config
    from app.services import ai_coach, ai_provider_call, ai_spend_guard
    from app.services.response_formatter import COACH_FALLBACKS
    try:
        from app.services.ai_coach import _COACH_FALLBACKS as coach_tool_fallbacks
    except ImportError:
        coach_tool_fallbacks = {}
    soft = set()
    for table in (COACH_FALLBACKS, coach_tool_fallbacks):
        for texts in table.values():
            soft.update(t for t in texts.values() if isinstance(t, str))
    report = {
        "revision": config.load_build_revision(),
        "routing": config.AI_MODEL_ROUTING,
        "heavy_model": config.BEDROCK_SONNET55_MODEL or None,
        "light_model": config.BEDROCK_HAIKU55_MODEL or None,
        "bedrock_enabled": bool(config.BEDROCK_ENABLED),
        "bedrock_max_retries": int(ai_provider_call.BEDROCK_MAX_RETRIES),
        "openai_max_retries": int(ai_provider_call.OPENAI_MAX_RETRIES),
        "max_attempts": {"bedrock": ai_provider_call._max_attempts("bedrock"),
                         "openai": ai_provider_call._max_attempts("openai")},
        "ai_recovery_enabled": bool(config.AI_RECOVERY_ENABLED),
        "ai_chat_quota_enabled": bool(config.AI_CHAT_QUOTA_ENABLED),
        "spend_guard_enabled": bool(ai_spend_guard.ENABLED),
        "spend_guard_redis_configured": bool(os.environ.get("REDIS_URL")),
        "spend_limits": {"/".join(k): v for k, v in sorted(ai_spend_guard.LIMITS.items())},
        "coach_turn_reserve": getattr(ai_spend_guard, "COACH_TURN_RESERVE", None),
        "coach_tool_loop_cap": getattr(ai_coach, "_COACH_TOOL_LOOP_CAP", None),
        "flags_env": {name: _flag(name) for name in FLAG_ENV},
        "soft_error_texts": sorted(soft),
    }
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
